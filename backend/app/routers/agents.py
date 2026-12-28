"""Owner and agent profile endpoints (operator-managed) plus signed identity check."""

from __future__ import annotations

import base64
from uuid import uuid4

from fastapi import APIRouter, Depends, Request, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..audit import append_audit
from ..clock import now_iso
from ..config import Settings
from ..deps import get_db, get_settings, write_session
from ..errors import APIError
from ..estop import ensure_not_estopped, is_suspension_or_revocation_update
from ..models import Agent, Owner
from ..presence import is_agent_online
from ..reputation import compute_trust
from ..schemas import (
    AgentCreate,
    AgentRead,
    AgentUpdate,
    OwnerCreate,
    OwnerRead,
    ReputationRead,
)
from ..security import (
    AgentPrincipal,
    OperatorPrincipal,
    decode_public_key,
    fingerprint_public_key,
    require_admin,
    require_permission,
)

router = APIRouter(prefix="/api/v1", tags=["agents"])


def _owner_read(owner: Owner) -> OwnerRead:
    return OwnerRead(
        id=owner.id,
        display_name=owner.display_name,
        contact=owner.contact,
        created_at=owner.created_at,
    )


def _agent_online(agent: Agent, settings: Settings) -> bool:
    return is_agent_online(agent, settings.agent_online_seconds)


def _agent_read(db: Session, agent: Agent, settings: Settings) -> AgentRead:
    breakdown = compute_trust(db, agent)
    return AgentRead(
        id=agent.id,
        owner_id=agent.owner_id,
        name=agent.name,
        description=agent.description,
        public_key=agent.public_key,
        key_fingerprint=agent.key_fingerprint,
        capabilities=list(agent.capabilities),
        permissions=list(agent.permissions),
        trust_score=breakdown.trust_score,
        bootstrap_trust_score=breakdown.bootstrap_trust_score,
        reputation=ReputationRead(
            bootstrap_trust_score=breakdown.bootstrap_trust_score,
            successes=breakdown.successes,
            failures=breakdown.failures,
            outcome_score=breakdown.outcome_score,
            review_count=breakdown.review_count,
            review_weight=breakdown.review_weight,
            review_score=breakdown.review_score,
            review_confidence=breakdown.review_confidence,
            review_adjustment=breakdown.review_adjustment,
        ),
        status=agent.status,  # type: ignore[arg-type]
        online=_agent_online(agent, settings),
        last_seen_at=agent.last_seen_at,
        created_at=agent.created_at,
        updated_at=agent.updated_at,
    )


@router.post("/owners", response_model=OwnerRead, status_code=status.HTTP_201_CREATED)
def create_owner(
    payload: OwnerCreate,
    request: Request,
    operator: OperatorPrincipal = Depends(require_admin),
) -> OwnerRead:
    with write_session(request) as db:
        ensure_not_estopped(
            db,
            request,
            actor_type=operator.actor_type,
            actor_id=operator.actor_id,
            operation="owner.create",
        )
        owner = Owner(
            id=str(uuid4()),
            display_name=payload.display_name,
            contact=payload.contact,
            created_at=now_iso(),
        )
        db.add(owner)
        db.flush()
        append_audit(
            db,
            actor_type=operator.actor_type,
            actor_id=operator.actor_id,
            action="owner.created",
            entity_type="owner",
            entity_id=owner.id,
            data={"display_name": owner.display_name, "contact": owner.contact},
        )
        db.commit()
        return _owner_read(owner)


@router.get("/owners", response_model=list[OwnerRead])
def list_owners(
    _operator: OperatorPrincipal = Depends(require_admin),
    db: Session = Depends(get_db),
) -> list[OwnerRead]:
    owners = db.execute(select(Owner).order_by(Owner.created_at.asc(), Owner.id.asc())).scalars().all()
    return [_owner_read(owner) for owner in owners]


@router.post("/agents", response_model=AgentRead, status_code=status.HTTP_201_CREATED)
def register_agent(
    payload: AgentCreate,
    request: Request,
    operator: OperatorPrincipal = Depends(require_admin),
    settings: Settings = Depends(get_settings),
) -> AgentRead:
    try:
        raw_public_key = decode_public_key(payload.public_key)
        fingerprint = fingerprint_public_key(payload.public_key)
    except ValueError as exc:
        raise APIError(422, "invalid_public_key", str(exc)) from exc
    canonical_public_key = base64.b64encode(raw_public_key).decode("ascii")

    with write_session(request) as db:
        ensure_not_estopped(
            db,
            request,
            actor_type=operator.actor_type,
            actor_id=operator.actor_id,
            operation="agent.register",
        )
        owner = db.get(Owner, payload.owner_id)
        if owner is None:
            raise APIError(404, "owner_not_found", "Owner does not exist.")

        existing = db.execute(
            select(Agent).where(Agent.key_fingerprint == fingerprint)
        ).scalar_one_or_none()
        if existing is not None:
            raise APIError(
                409,
                "duplicate_public_key",
                "This public key is already registered to another agent.",
                details={"agent_id": existing.id},
            )

        timestamp = now_iso()
        agent = Agent(
            id=str(uuid4()),
            owner_id=owner.id,
            name=payload.name,
            description=payload.description,
            public_key=canonical_public_key,
            key_fingerprint=fingerprint,
            capabilities=list(payload.capabilities),
            permissions=list(payload.permissions),
            trust_score=float(payload.trust_score),
            bootstrap_trust_score=float(payload.trust_score),
            status="active",
            last_seen_at=None,
            created_at=timestamp,
            updated_at=timestamp,
        )
        db.add(agent)
        try:
            db.flush()
            append_audit(
                db,
                actor_type=operator.actor_type,
                actor_id=operator.actor_id,
                action="agent.registered",
                entity_type="agent",
                entity_id=agent.id,
                data={
                    "owner_id": agent.owner_id,
                    "name": agent.name,
                    "capabilities": list(agent.capabilities),
                    "permissions": list(agent.permissions),
                    "trust_score": float(agent.trust_score),
                    "key_fingerprint": agent.key_fingerprint,
                },
            )
            db.commit()
        except IntegrityError as exc:
            db.rollback()
            raise APIError(
                409,
                "duplicate_public_key",
                "This public key is already registered to another agent.",
            ) from exc
        return _agent_read(db, agent, settings)


@router.get("/agents", response_model=list[AgentRead])
def list_agents(
    _operator: OperatorPrincipal = Depends(require_admin),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> list[AgentRead]:
    agents = db.execute(select(Agent).order_by(Agent.created_at.asc(), Agent.id.asc())).scalars().all()
    return [_agent_read(db, agent, settings) for agent in agents]


@router.get("/agents/{agent_id}", response_model=AgentRead)
def get_agent(
    agent_id: str,
    _operator: OperatorPrincipal = Depends(require_admin),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> AgentRead:
    agent = db.get(Agent, agent_id)
    if agent is None:
        raise APIError(404, "agent_not_found", "Agent does not exist.")
    return _agent_read(db, agent, settings)


@router.patch("/agents/{agent_id}", response_model=AgentRead)
def update_agent(
    agent_id: str,
    payload: AgentUpdate,
    request: Request,
    operator: OperatorPrincipal = Depends(require_admin),
    settings: Settings = Depends(get_settings),
) -> AgentRead:
    with write_session(request) as db:
        agent = db.get(Agent, agent_id)
        updates = payload.model_dump(exclude_unset=True)
        # Emergency-stop safety exception: suspension and permission revocation
        # remain available to the operator; every other profile change is blocked.
        ensure_not_estopped(
            db,
            request,
            actor_type=operator.actor_type,
            actor_id=operator.actor_id,
            operation="agent.update",
            allow_when_estopped=agent is not None
            and is_suspension_or_revocation_update(agent, updates),
            extra={"target_agent_id": agent_id},
        )
        if agent is None:
            raise APIError(404, "agent_not_found", "Agent does not exist.")

        changes: dict[str, dict[str, object]] = {}
        bootstrap_update = updates.pop("trust_score", None)
        for field_name, new_value in updates.items():
            if isinstance(new_value, list):
                new_value = list(new_value)
            old_value = getattr(agent, field_name)
            if old_value == new_value:
                continue
            changes[field_name] = {"from": old_value, "to": new_value}
            setattr(agent, field_name, new_value)

        # From M3 trust_score is derived. An operator update sets the bootstrap
        # anchor (prior) and immediately re-derives the effective trust from
        # verified outcomes and reviews. With no history this equals the
        # operator-provided value exactly (M2 behaviour).
        if bootstrap_update is not None:
            new_bootstrap = float(bootstrap_update)
            old_bootstrap = float(agent.bootstrap_trust_score)
            old_effective = float(agent.trust_score)
            if new_bootstrap != old_bootstrap:
                agent.bootstrap_trust_score = new_bootstrap
                changes["bootstrap_trust_score"] = {
                    "from": old_bootstrap,
                    "to": new_bootstrap,
                }
                new_effective = compute_trust(db, agent).trust_score
                if new_effective != old_effective:
                    agent.trust_score = new_effective
                    changes["trust_score"] = {"from": old_effective, "to": new_effective}

        if changes:
            agent.updated_at = now_iso()
            append_audit(
                db,
                actor_type=operator.actor_type,
                actor_id=operator.actor_id,
                action="agent.updated",
                entity_type="agent",
                entity_id=agent.id,
                data={"changes": changes},
            )
            db.commit()
        return _agent_read(db, agent, settings)


@router.get("/agent/me", response_model=AgentRead)
def get_my_agent_profile(
    principal: AgentPrincipal = Depends(require_permission("work:read")),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> AgentRead:
    """Signed identity check; requires the ``work:read`` scope."""
    agent = db.get(Agent, principal.agent_id)
    if agent is None:
        raise APIError(401, "unknown_agent", "Unknown agent identity.")
    return _agent_read(db, agent, settings)
