"""Pydantic request and response schemas for M0-M4 and emergency stop."""

from __future__ import annotations

import re
from typing import Annotated, Any, Literal
from uuid import UUID

from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
)

Permission = Literal["work:read", "work:write", "review:write", "discover"]
AgentStatus = Literal["active", "suspended"]
TaskTemplate = Literal["verified_brief"]
TaskStatus = Literal[
    "blocked",
    "open",
    "assigned",
    "in_progress",
    "awaiting_acceptance",
    "completed",
    "cancelled",
]
AssignmentRole = Literal["scout", "scribe", "auditor"]
AssignmentStatus = Literal["assigned", "in_progress", "completed", "failed", "cancelled"]
AssignmentTargetStatus = Literal["in_progress", "completed", "failed", "cancelled"]
ArtifactType = Literal["research", "synthesis", "verification"]
ArtifactStatus = Literal["accepted", "rejected"]

DEFAULT_PERMISSIONS: tuple[Permission, ...] = ("discover", "work:read")
_CAPABILITY_RE = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")


def _reject_boolean_fraction(value: Any) -> Any:
    if isinstance(value, bool):
        raise ValueError("must be a number between 0.0 and 1.0, not a boolean")
    return value


def _strict_integer(value: Any) -> Any:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError("must be an integer, not a boolean, float or string")
    return value


# Trust scores, thresholds and min_trust overrides are finite fractions in [0, 1].
Fraction = Annotated[
    float,
    BeforeValidator(_reject_boolean_fraction),
    Field(ge=0.0, le=1.0, allow_inf_nan=False),
]


class _StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, allow_inf_nan=False)


def _normalize_capabilities(value: list[str]) -> list[str]:
    normalized: set[str] = set()
    for item in value:
        candidate = item.strip().lower()
        if not _CAPABILITY_RE.fullmatch(candidate):
            raise ValueError(
                "capability must match ^[a-z][a-z0-9_-]{0,31}$ "
                "(lowercase letters, digits, '_' or '-')"
            )
        normalized.add(candidate)
    return sorted(normalized)


def _normalize_permissions(value: list[Permission]) -> list[Permission]:
    return sorted(set(value))  # type: ignore[return-value]


def _blank_to_none(value: str | None) -> str | None:
    return value or None


class OwnerCreate(_StrictModel):
    display_name: str = Field(min_length=1, max_length=80)
    contact: str | None = Field(default=None, max_length=200)

    @field_validator("contact")
    @classmethod
    def _blank_contact_is_none(cls, value: str | None) -> str | None:
        return value or None


class OwnerRead(_StrictModel):
    id: str
    display_name: str
    contact: str | None
    created_at: str


class AgentCreate(_StrictModel):
    owner_id: str = Field(min_length=1, max_length=36)
    name: str = Field(min_length=1, max_length=80)
    description: str = Field(default="", max_length=500)
    public_key: str = Field(min_length=1, max_length=128)
    capabilities: list[str] = Field(min_length=1, max_length=20)
    permissions: list[Permission] = Field(
        default_factory=lambda: list(DEFAULT_PERMISSIONS), max_length=10
    )
    trust_score: Fraction = 0.5

    @field_validator("capabilities")
    @classmethod
    def _capabilities(cls, value: list[str]) -> list[str]:
        return _normalize_capabilities(value)

    @field_validator("permissions")
    @classmethod
    def _permissions(cls, value: list[Permission]) -> list[Permission]:
        return _normalize_permissions(value)


class AgentUpdate(_StrictModel):
    name: str | None = Field(default=None, min_length=1, max_length=80)
    description: str | None = Field(default=None, max_length=500)
    capabilities: list[str] | None = Field(default=None, min_length=1, max_length=20)
    permissions: list[Permission] | None = Field(default=None, max_length=10)
    trust_score: Fraction | None = None
    status: AgentStatus | None = None

    @field_validator("capabilities")
    @classmethod
    def _capabilities(cls, value: list[str] | None) -> list[str] | None:
        return None if value is None else _normalize_capabilities(value)

    @field_validator("permissions")
    @classmethod
    def _permissions(cls, value: list[Permission] | None) -> list[Permission] | None:
        return None if value is None else _normalize_permissions(value)

    @model_validator(mode="after")
    def _require_mutable_fields(self) -> "AgentUpdate":
        if not self.model_fields_set:
            raise ValueError("At least one field must be provided.")
        for field_name in self.model_fields_set:
            if getattr(self, field_name) is None:
                raise ValueError(f"{field_name} cannot be null.")
        return self


class ReputationRead(_StrictModel):
    """Explainable trust breakdown: verified outcomes first, bounded reviews second."""

    bootstrap_trust_score: float
    successes: int
    failures: int
    outcome_score: float
    review_count: int
    review_weight: float
    review_score: float | None
    review_confidence: float
    review_adjustment: float


class AgentRead(_StrictModel):
    id: str
    owner_id: str
    name: str
    description: str
    public_key: str
    key_fingerprint: str
    capabilities: list[str]
    permissions: list[str]
    trust_score: float
    bootstrap_trust_score: float
    reputation: ReputationRead
    status: AgentStatus
    online: bool
    last_seen_at: str | None
    created_at: str
    updated_at: str


class AuditEntry(_StrictModel):
    id: int
    ts: str
    actor_type: str
    actor_id: str
    action: str
    entity_type: str | None
    entity_id: str | None
    task_id: str | None
    data: dict[str, Any]
    prev_hash: str
    entry_hash: str


class AuditListResponse(_StrictModel):
    items: list[AuditEntry]
    next_after_id: int


class AuditVerifyResponse(_StrictModel):
    valid: bool
    checked: int
    first_bad_id: int | None = None
    reason: str | None = None


class HeartbeatResponse(_StrictModel):
    agent_id: str
    server_time: str
    estop_active: bool
    heartbeat_interval_seconds: int


class SystemStatusResponse(_StrictModel):
    estop_active: bool
    estop_reason: str | None
    estop_at: str | None
    server_time: str


class EstopActivate(_StrictModel):
    reason: str = Field(min_length=1, max_length=300)


class EstopReset(_StrictModel):
    reason: str | None = Field(default=None, max_length=300)

    @field_validator("reason")
    @classmethod
    def _reason(cls, value: str | None) -> str | None:
        return _blank_to_none(value)


class HealthResponse(_StrictModel):
    status: Literal["ok"]


# ---------------------------------------------------------------------------
# Discovery and explainable ranking
# ---------------------------------------------------------------------------


class CandidateFactor(_StrictModel):
    name: str
    value: float
    weight: float
    contribution: float
    description: str


class RankedCandidate(_StrictModel):
    rank: int
    agent_id: str
    name: str
    score: float
    trust_score: float
    online: bool
    available: bool
    heartbeat_age_seconds: float
    factors: list[CandidateFactor]
    reasons: list[str]


class ExcludedAgent(_StrictModel):
    agent_id: str
    name: str
    exclusion_reasons: list[str]


class RoleCandidateReport(_StrictModel):
    role: AssignmentRole
    capability: str
    candidates: list[RankedCandidate]
    excluded: list[ExcludedAgent]
    selected_agent_id: str | None = None


class AssignmentReport(_StrictModel):
    attempted_at: str
    min_trust_score: float
    required_permissions: list[str]
    roles: list[RoleCandidateReport]
    feasible: bool
    unfilled_roles: list[str]
    summary: str


class DiscoveryResponse(_StrictModel):
    capability: str
    min_trust_score: float
    required_permissions: list[str]
    considered: int
    eligible: int
    candidates: list[RankedCandidate]
    excluded: list[ExcludedAgent]


# ---------------------------------------------------------------------------
# Tasks and assignments
# ---------------------------------------------------------------------------


class TaskCreate(_StrictModel):
    title: str = Field(min_length=1, max_length=160)
    description: str = Field(default="", max_length=4000)
    template: TaskTemplate = "verified_brief"
    depends_on: list[str] = Field(default_factory=list, max_length=20)
    min_trust_score: Fraction | None = None
    auto_assign: bool = True

    @field_validator("depends_on")
    @classmethod
    def _dependencies(cls, value: list[str]) -> list[str]:
        normalized: list[str] = []
        for item in value:
            try:
                normalized.append(str(UUID(item)))
            except ValueError as exc:
                raise ValueError("depends_on entries must be task UUIDs") from exc
        if len(set(normalized)) != len(normalized):
            raise ValueError("depends_on cannot contain duplicate task IDs")
        return normalized


class AssignmentUpdate(_StrictModel):
    status: AssignmentTargetStatus
    reason: str | None = Field(default=None, max_length=300)

    @field_validator("reason")
    @classmethod
    def _reason(cls, value: str | None) -> str | None:
        return _blank_to_none(value)


class TaskCancel(_StrictModel):
    reason: str | None = Field(default=None, max_length=300)

    @field_validator("reason")
    @classmethod
    def _reason(cls, value: str | None) -> str | None:
        return _blank_to_none(value)


class TaskAssignmentRead(_StrictModel):
    id: str
    task_id: str
    role: AssignmentRole
    required_capability: str
    agent_id: str
    agent_name: str
    status: AssignmentStatus
    match_score: float
    match_factors: list[CandidateFactor]
    is_understudy: bool
    assigned_at: str
    started_at: str | None
    completed_at: str | None
    updated_at: str
    status_reason: str | None


class TaskRead(_StrictModel):
    id: str
    title: str
    description: str
    template: TaskTemplate
    status: TaskStatus
    min_trust_score: float
    auto_assign: bool
    depends_on: list[str]
    blocked_by: list[str]
    assignments: list[TaskAssignmentRead]
    assignment_report: AssignmentReport | None
    created_at: str
    updated_at: str
    completed_at: str | None


class AgentTaskRead(_StrictModel):
    """One assignment as seen by the signed agent it belongs to."""

    assignment_id: str
    task_id: str
    title: str
    description: str
    template: TaskTemplate
    task_status: TaskStatus
    role: AssignmentRole
    required_capability: str
    assignment_status: AssignmentStatus
    match_score: float
    match_factors: list[CandidateFactor]
    is_understudy: bool
    assigned_at: str
    started_at: str | None
    completed_at: str | None
    updated_at: str
    status_reason: str | None
    depends_on: list[str]
    blocked_by: list[str]


# ---------------------------------------------------------------------------
# Work submissions, artifacts and human acceptance (M3)
# ---------------------------------------------------------------------------


class SubmissionCreate(_StrictModel):
    """Role-specific work content; the deterministic validator checks its shape."""

    content: dict[str, Any]


class ValidationCheckRead(_StrictModel):
    name: str
    passed: bool
    message: str


class ValidationRead(_StrictModel):
    validator: str
    valid: bool
    checks: list[ValidationCheckRead]
    errors: list[str]
    evidence: dict[str, Any]


class ArtifactRead(_StrictModel):
    id: str
    task_id: str
    assignment_id: str
    agent_id: str
    role: AssignmentRole
    artifact_type: ArtifactType
    status: ArtifactStatus
    sha256: str
    hash_valid: bool
    content: dict[str, Any]
    references: dict[str, Any] | None
    validation: ValidationRead
    rejected_by: str | None
    rejection_reason: str | None
    submitted_at: str
    validated_at: str


class RematchAssignmentRead(_StrictModel):
    assignment_id: str
    role: AssignmentRole
    agent_id: str
    is_understudy: bool


class RematchSummary(_StrictModel):
    attempted: bool
    feasible: bool | None = None
    assignments: list[RematchAssignmentRead] = Field(default_factory=list)
    unfilled_roles: list[AssignmentRole] = Field(default_factory=list)
    summary: str | None = None


class SubmissionResponse(_StrictModel):
    accepted: bool
    task_id: str
    assignment_id: str
    role: AssignmentRole
    assignment_status: AssignmentStatus
    artifact: ArtifactRead
    task_status: TaskStatus
    rematch: RematchSummary


class TaskAccept(_StrictModel):
    reason: str | None = Field(default=None, max_length=300)

    @field_validator("reason")
    @classmethod
    def _reason(cls, value: str | None) -> str | None:
        return _blank_to_none(value)


class TaskReject(_StrictModel):
    reason: str = Field(min_length=1, max_length=300)


# ---------------------------------------------------------------------------
# Task-linked reviews (M3)
# ---------------------------------------------------------------------------

Rating = Annotated[
    int,
    BeforeValidator(_strict_integer),
    Field(ge=1, le=5),
]


class ReviewCreate(_StrictModel):
    reviewee_agent_id: str = Field(min_length=1, max_length=36)
    rating: Rating
    comment: str | None = Field(default=None, max_length=1000)

    @field_validator("reviewee_agent_id")
    @classmethod
    def _reviewee_uuid(cls, value: str) -> str:
        try:
            return str(UUID(value))
        except ValueError as exc:
            raise ValueError("reviewee_agent_id must be an agent UUID") from exc

    @field_validator("comment")
    @classmethod
    def _comment(cls, value: str | None) -> str | None:
        return _blank_to_none(value)


class ReviewRead(_StrictModel):
    id: str
    task_id: str
    reviewer_agent_id: str
    reviewer_name: str
    reviewee_agent_id: str
    reviewee_name: str
    rating: int
    comment: str | None
    weight: float
    created_at: str
