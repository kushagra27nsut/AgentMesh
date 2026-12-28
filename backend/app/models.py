"""SQLAlchemy models for the AgentMesh modular monolith (M0-M3 tables)."""

from __future__ import annotations

from sqlalchemy import JSON, Boolean, Float, ForeignKey, Index, Integer, String, Text, text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


class Owner(Base):
    __tablename__ = "owners"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    display_name: Mapped[str] = mapped_column(String(80), nullable=False)
    contact: Mapped[str | None] = mapped_column(String(200), nullable=True)
    created_at: Mapped[str] = mapped_column(String(32), nullable=False)


class Agent(Base):
    __tablename__ = "agents"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    owner_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("owners.id", ondelete="RESTRICT"), nullable=False
    )
    name: Mapped[str] = mapped_column(String(80), nullable=False)
    description: Mapped[str] = mapped_column(String(500), nullable=False, default="")
    public_key: Mapped[str] = mapped_column(String(64), nullable=False)
    key_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False, unique=True, index=True)
    capabilities: Mapped[list[str]] = mapped_column(JSON, nullable=False)
    permissions: Mapped[list[str]] = mapped_column(JSON, nullable=False)
    # Effective trust score used by discovery and assignment. From M3 onward it
    # is derived from verified task outcomes plus bounded, anti-collusion
    # weighted reviews by ``reputation.compute_trust``. ``bootstrap_trust_score``
    # is the operator-provided anchor (prior) for that formula.
    trust_score: Mapped[float] = mapped_column(Float, nullable=False, default=0.5)
    bootstrap_trust_score: Mapped[float] = mapped_column(Float, nullable=False, default=0.5)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="active")
    last_seen_at: Mapped[str | None] = mapped_column(String(32), nullable=True)
    created_at: Mapped[str] = mapped_column(String(32), nullable=False)
    updated_at: Mapped[str] = mapped_column(String(32), nullable=False)

    __table_args__ = (Index("ix_agents_owner_id", "owner_id"),)


class AuditLog(Base):
    """Append-only, hash-chained audit trail. Rows are never updated or deleted by the app."""

    __tablename__ = "audit_logs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    ts: Mapped[str] = mapped_column(String(32), nullable=False)
    actor_type: Mapped[str] = mapped_column(String(32), nullable=False)
    actor_id: Mapped[str] = mapped_column(String(64), nullable=False)
    action: Mapped[str] = mapped_column(String(64), nullable=False)
    entity_type: Mapped[str | None] = mapped_column(String(64), nullable=True)
    entity_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    task_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    data_json: Mapped[str] = mapped_column(Text, nullable=False)
    prev_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    entry_hash: Mapped[str] = mapped_column(String(64), nullable=False)

    __table_args__ = (Index("ix_audit_logs_task_id", "task_id"),)


class AuditAnchor(Base):
    """Single-row chain tip stored outside audit_logs (id=1).

    The hash chain alone cannot detect deletion of a suffix of the newest rows:
    the remaining prefix is still internally valid. This anchor records the
    expected tip id, entry count and hash so truncation is detected. It is
    updated in the same transaction as every append.
    """

    __tablename__ = "audit_anchor"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    last_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    entry_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    last_hash: Mapped[str] = mapped_column(String(64), nullable=False)


class SystemState(Base):
    """Single-row global state (id=1). E-stop mutation endpoints arrive in a later milestone."""

    __tablename__ = "system_state"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    estop_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    estop_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    estop_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    estop_at: Mapped[str | None] = mapped_column(String(32), nullable=True)
    updated_at: Mapped[str] = mapped_column(String(32), nullable=False)


class AuthNonce(Base):
    """Spent nonces. Inserted in an independent transaction before a signed request runs."""

    __tablename__ = "auth_nonces"

    agent_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("agents.id", ondelete="CASCADE"), primary_key=True
    )
    nonce: Mapped[str] = mapped_column(String(128), primary_key=True)
    expires_at: Mapped[str] = mapped_column(String(32), nullable=False, index=True)


class Task(Base):
    """A unit of work posted to AgentMesh.

    ``status`` transitions: blocked -> open -> assigned -> in_progress ->
    awaiting_acceptance -> completed. Work submitted by agents must pass the
    deterministic validators; when every role is completed that way the task
    waits for human acceptance. Operator-driven manual completion (PATCH) still
    completes a task directly (M2 behaviour). Open/assigned/in_progress can
    return to open when an assignment fails or is cancelled, and cancellation is
    available before completion. A task with uncompleted dependencies is
    ``blocked`` and cannot be assigned.
    """

    __tablename__ = "tasks"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    title: Mapped[str] = mapped_column(String(160), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    template: Mapped[str] = mapped_column(String(32), nullable=False, default="verified_brief")
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="open")
    min_trust_score: Mapped[float] = mapped_column(Float, nullable=False)
    auto_assign: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    # Latest explainable auto-assignment attempt (role candidates, exclusions,
    # selected agents, unfilled roles). JSON because it is a report snapshot.
    assignment_report: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    # True once every role has completed through validated agent submissions
    # and the task is waiting for the operator to accept or reject the work.
    awaiting_acceptance: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    created_at: Mapped[str] = mapped_column(String(32), nullable=False)
    updated_at: Mapped[str] = mapped_column(String(32), nullable=False)
    completed_at: Mapped[str | None] = mapped_column(String(32), nullable=True)

    __table_args__ = (Index("ix_tasks_status", "status"),)


class TaskDependency(Base):
    """``task_id`` cannot be assigned or completed before ``depends_on_task_id`` completes."""

    __tablename__ = "task_dependencies"

    task_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("tasks.id", ondelete="CASCADE"), primary_key=True
    )
    depends_on_task_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("tasks.id", ondelete="RESTRICT"), primary_key=True
    )

    __table_args__ = (Index("ix_task_dependencies_depends_on", "depends_on_task_id"),)


class TaskAssignment(Base):
    """One role slot assignment. Failed/cancelled rows remain as history."""

    __tablename__ = "task_assignments"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    task_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("tasks.id", ondelete="CASCADE"), nullable=False
    )
    role: Mapped[str] = mapped_column(String(32), nullable=False)
    required_capability: Mapped[str] = mapped_column(String(64), nullable=False)
    agent_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("agents.id", ondelete="RESTRICT"), nullable=False
    )
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="assigned")
    match_score: Mapped[float] = mapped_column(Float, nullable=False)
    match_factors: Mapped[list[dict]] = mapped_column(JSON, nullable=False)
    # True when this row fills the scribe slot after an earlier scribe on the
    # same task failed or was rejected (understudy fallback).
    is_understudy: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    assigned_at: Mapped[str] = mapped_column(String(32), nullable=False)
    started_at: Mapped[str | None] = mapped_column(String(32), nullable=True)
    completed_at: Mapped[str | None] = mapped_column(String(32), nullable=True)
    updated_at: Mapped[str] = mapped_column(String(32), nullable=False)
    status_reason: Mapped[str | None] = mapped_column(String(300), nullable=True)

    __table_args__ = (
        Index("ix_task_assignments_task_id", "task_id"),
        Index("ix_task_assignments_agent_id", "agent_id"),
        Index("ix_task_assignments_agent_status", "agent_id", "status"),
        # At most one active/completed assignment per role slot. A failed or
        # cancelled assignment is kept for history and its role can be refilled.
        Index(
            "ux_task_assignments_blocking_role",
            "task_id",
            "role",
            unique=True,
            sqlite_where=text("status IN ('assigned', 'in_progress', 'completed')"),
        ),
    )


class Artifact(Base):
    """Immutable work product submitted for one assignment (M3).

    ``content_json`` is canonical JSON; ``sha256`` is the SHA-256 of those exact
    UTF-8 bytes, so it changes if the stored content is tampered with.
    ``validation_evidence`` keeps the deterministic validator's checks and
    evidence. ``status`` is ``accepted`` (passed validation) or ``rejected``
    (failed a validator, or rejected by the human after acceptance review).
    """

    __tablename__ = "artifacts"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    task_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("tasks.id", ondelete="CASCADE"), nullable=False
    )
    assignment_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("task_assignments.id", ondelete="RESTRICT"), nullable=False, unique=True
    )
    agent_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("agents.id", ondelete="RESTRICT"), nullable=False
    )
    role: Mapped[str] = mapped_column(String(32), nullable=False)
    artifact_type: Mapped[str] = mapped_column(String(32), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    content_json: Mapped[str] = mapped_column(Text, nullable=False)
    sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    validation_evidence: Mapped[dict] = mapped_column(JSON, nullable=False)
    # Artifact IDs/hashes consumed as inputs (synthesis -> research; verification -> both).
    references: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    # "validator" or "human" when rejected, else NULL.
    rejected_by: Mapped[str | None] = mapped_column(String(16), nullable=True)
    rejection_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    submitted_at: Mapped[str] = mapped_column(String(32), nullable=False)
    validated_at: Mapped[str] = mapped_column(String(32), nullable=False)

    __table_args__ = (
        Index("ix_artifacts_task_id", "task_id"),
        Index("ix_artifacts_agent_id", "agent_id"),
    )


class Review(Base):
    """Task-linked review of one completed participant by another (M3).

    Reviews are immutable. ``weight`` is the anti-collusion effective weight:
    discounted for same-owner pairs and for reciprocal reviews on the same task.
    Reviews only nudge trust within a bounded influence in ``reputation.py``.
    """

    __tablename__ = "reviews"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    task_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("tasks.id", ondelete="CASCADE"), nullable=False
    )
    reviewer_agent_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("agents.id", ondelete="RESTRICT"), nullable=False
    )
    reviewee_agent_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("agents.id", ondelete="RESTRICT"), nullable=False
    )
    rating: Mapped[int] = mapped_column(Integer, nullable=False)
    comment: Mapped[str | None] = mapped_column(Text, nullable=True)
    weight: Mapped[float] = mapped_column(Float, nullable=False, default=1.0)
    created_at: Mapped[str] = mapped_column(String(32), nullable=False)

    __table_args__ = (
        Index("ix_reviews_task_id", "task_id"),
        Index("ix_reviews_reviewee_agent_id", "reviewee_agent_id"),
        Index(
            "ux_reviews_task_reviewer_reviewee",
            "task_id",
            "reviewer_agent_id",
            "reviewee_agent_id",
            unique=True,
        ),
    )
