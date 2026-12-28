"""Capability-based discovery, explainable ranking and distinct-agent selection.

Used by both the signed discovery endpoint and task auto-assignment so the ranking
and eligibility rules are identical in both places.

Eligibility for an assignable candidate (all must hold):
- active status (not suspended)
- online presence from a recent heartbeat
- ``work:read`` and ``work:write`` permissions
- requested capability in the agent's capability list
- ``trust_score >= min_trust_score`` (inclusive)
- not busy with another active assignment (and not already used by this task)

Ranking score for eligible candidates:
    score = 0.80 * trust_score + 0.20 * presence_freshness
where presence_freshness is 1.0 for a just-seen heartbeat and falls linearly to
0.0 at the online window boundary. ``heartbeat_age_seconds`` and every factor
are returned so the ranking is fully explainable.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from .clock import from_iso, utc_now
from .config import Settings
from .models import Agent, TaskAssignment
from .presence import is_agent_online, presence_age_seconds
from .schemas import (
    AssignmentReport,
    CandidateFactor,
    ExcludedAgent,
    RankedCandidate,
    RoleCandidateReport,
)

REQUIRED_WORK_PERMISSIONS: tuple[str, ...] = ("work:read", "work:write")
TRUST_WEIGHT = 0.8
PRESENCE_WEIGHT = 0.2
ACTIVE_ASSIGNMENT_STATUSES: tuple[str, ...] = ("assigned", "in_progress")


@dataclass(frozen=True)
class RoleRequirement:
    role: str
    capability: str


@dataclass(frozen=True)
class CandidateEvaluation:
    considered: int
    candidates: list[RankedCandidate]
    excluded: list[ExcludedAgent]

    @property
    def eligible(self) -> int:
        return len(self.candidates)


def load_busy_agent_ids(db: Session) -> set[str]:
    """Agents holding an assigned/in_progress assignment on any task."""
    rows = db.execute(
        select(TaskAssignment.agent_id)
        .where(TaskAssignment.status.in_(ACTIVE_ASSIGNMENT_STATUSES))
        .distinct()
    ).scalars()
    return set(rows)


def _exclusion_reasons(
    agent: Agent,
    *,
    capability: str,
    min_trust_score: float,
    settings: Settings,
    now,
    busy_agent_ids: set[str],
    extra_exclusions: Mapping[str, str],
) -> list[str]:
    reasons: list[str] = []
    if capability not in (agent.capabilities or []):
        reasons.append(f"missing_capability:{capability}")
    if agent.status != "active":
        reasons.append("agent_suspended")
    if not is_agent_online(agent, settings.agent_online_seconds, now):
        reasons.append("agent_offline")
    permissions = set(agent.permissions or [])
    for permission in REQUIRED_WORK_PERMISSIONS:
        if permission not in permissions:
            reasons.append(f"missing_permission:{permission}")
    trust = float(agent.trust_score)
    if trust < min_trust_score:
        reasons.append(f"trust_below_threshold:{trust:g}<{min_trust_score:g}")
    extra_reason = extra_exclusions.get(agent.id)
    if extra_reason is not None:
        reasons.append(extra_reason)
    elif agent.id in busy_agent_ids:
        reasons.append("agent_busy")
    return reasons


def evaluate_candidates(
    db: Session,
    *,
    capability: str,
    min_trust_score: float,
    settings: Settings,
    now=None,
    busy_agent_ids: set[str] | None = None,
    extra_exclusions: Mapping[str, str] | None = None,
) -> CandidateEvaluation:
    """Evaluate all agents for one capability and return ranked eligible plus excluded."""
    reference_now = now or utc_now()
    busy = busy_agent_ids if busy_agent_ids is not None else load_busy_agent_ids(db)
    extra = extra_exclusions or {}

    agents = db.execute(select(Agent).order_by(Agent.id.asc())).scalars().all()
    ranked: list[RankedCandidate] = []
    excluded: list[ExcludedAgent] = []

    for agent in agents:
        reasons = _exclusion_reasons(
            agent,
            capability=capability,
            min_trust_score=min_trust_score,
            settings=settings,
            now=reference_now,
            busy_agent_ids=busy,
            extra_exclusions=extra,
        )
        if reasons:
            excluded.append(
                ExcludedAgent(
                    agent_id=agent.id,
                    name=agent.name,
                    exclusion_reasons=reasons,
                )
            )
            continue

        age = max(0.0, presence_age_seconds(agent, reference_now) or 0.0)
        freshness = max(0.0, min(1.0, 1.0 - age / settings.agent_online_seconds))
        trust = round(float(agent.trust_score), 6)
        freshness_rounded = round(freshness, 6)
        trust_contribution = round(trust * TRUST_WEIGHT, 6)
        presence_contribution = round(freshness_rounded * PRESENCE_WEIGHT, 6)
        score = round(trust_contribution + presence_contribution, 6)

        factors = [
            CandidateFactor(
                name="trust",
                value=trust,
                weight=TRUST_WEIGHT,
                contribution=trust_contribution,
                description=f"trust_score {trust:.4f} x weight {TRUST_WEIGHT:.2f}",
            ),
            CandidateFactor(
                name="presence_freshness",
                value=freshness_rounded,
                weight=PRESENCE_WEIGHT,
                contribution=presence_contribution,
                description=(
                    f"heartbeat age {age:.3f}s against "
                    f"{settings.agent_online_seconds}s online window"
                ),
            ),
        ]
        candidate_reasons = [
            f"capability:{capability}",
            "status:active",
            "presence:online",
            "availability:free",
            *[f"permission:{permission}" for permission in REQUIRED_WORK_PERMISSIONS],
            f"trust_score:{trust:.4f}>={float(min_trust_score):.4f}",
        ]
        ranked.append(
            RankedCandidate(
                rank=0,
                agent_id=agent.id,
                name=agent.name,
                score=score,
                trust_score=trust,
                online=True,
                available=True,
                heartbeat_age_seconds=round(age, 3),
                factors=factors,
                reasons=candidate_reasons,
            )
        )

    ranked.sort(key=lambda candidate: (-candidate.score, candidate.agent_id))
    ranked = [
        candidate.model_copy(update={"rank": index})
        for index, candidate in enumerate(ranked, start=1)
    ]
    return CandidateEvaluation(
        considered=len(agents),
        candidates=ranked,
        excluded=excluded,
    )


def select_distinct_assignments(
    role_reports: Sequence[RoleCandidateReport],
) -> dict[str, RankedCandidate]:
    """Pick one distinct candidate per role, maximizing total score.

    Deterministic: ties keep the lexicographically best rank tuple because
    candidates are explored in rank order and a later equal score does not
    replace the first optimum found. With only three roles this exhaustive
    search is tiny and avoids greedy failures when one agent is the only fit
    for a role that another role would otherwise take.
    """
    if not role_reports or any(not report.candidates for report in role_reports):
        return {}

    count = len(role_reports)
    candidates_by_role = [list(report.candidates) for report in role_reports]
    suffix_upper_bound = [0.0] * (count + 1)
    for index in range(count - 1, -1, -1):
        suffix_upper_bound[index] = (
            suffix_upper_bound[index + 1] + candidates_by_role[index][0].score
        )

    best_total = -1.0
    best: dict[str, RankedCandidate] | None = None
    chosen: list[RankedCandidate | None] = [None] * count

    def search(index: int, used_agents: set[str], total: float) -> None:
        nonlocal best_total, best
        if index == count:
            if total > best_total + 1e-9:
                best_total = total
                best = {
                    role_reports[i].role: chosen[i]
                    for i in range(count)
                    if chosen[i] is not None
                }
            return
        if best is not None and total + suffix_upper_bound[index] <= best_total + 1e-9:
            return
        for candidate in candidates_by_role[index]:
            if candidate.agent_id in used_agents:
                continue
            chosen[index] = candidate
            used_agents.add(candidate.agent_id)
            search(index + 1, used_agents, round(total + candidate.score, 6))
            used_agents.remove(candidate.agent_id)
            chosen[index] = None

    search(0, set(), 0.0)
    return best or {}


def build_assignment_report(
    db: Session,
    roles: Sequence[RoleRequirement],
    *,
    min_trust_score: float,
    settings: Settings,
    now_text: str,
    busy_agent_ids: set[str] | None = None,
    extra_exclusions: Mapping[str, str] | None = None,
) -> tuple[AssignmentReport, dict[str, RankedCandidate]]:
    """Evaluate open roles and select distinct agents for all of them (or none)."""
    reference_now = from_iso(now_text)
    busy = busy_agent_ids if busy_agent_ids is not None else load_busy_agent_ids(db)
    extra = extra_exclusions or {}

    reports: list[RoleCandidateReport] = []
    for requirement in roles:
        evaluation = evaluate_candidates(
            db,
            capability=requirement.capability,
            min_trust_score=min_trust_score,
            settings=settings,
            now=reference_now,
            busy_agent_ids=busy,
            extra_exclusions=extra,
        )
        reports.append(
            RoleCandidateReport(
                role=requirement.role,  # type: ignore[arg-type]
                capability=requirement.capability,
                candidates=evaluation.candidates,
                excluded=evaluation.excluded,
                selected_agent_id=None,
            )
        )

    selected = select_distinct_assignments(reports)
    unfilled_roles = [report.role for report in reports if report.role not in selected]
    feasible = bool(reports) and not unfilled_roles

    for report in reports:
        chosen = selected.get(report.role)
        if chosen is not None:
            report.selected_agent_id = chosen.agent_id

    if not reports:
        summary = "No unfilled roles to assign."
    elif feasible:
        summary = (
            f"Selected {len(selected)} distinct agents for {len(reports)} open roles."
        )
    else:
        summary = (
            f"Could not fill all open roles atomically: found a distinct eligible "
            f"agent for {len(selected)} of {len(reports)} roles."
        )

    report = AssignmentReport(
        attempted_at=now_text,
        min_trust_score=float(min_trust_score),
        required_permissions=list(REQUIRED_WORK_PERMISSIONS),
        roles=reports,
        feasible=feasible,
        unfilled_roles=unfilled_roles,
        summary=summary,
    )
    return report, selected
