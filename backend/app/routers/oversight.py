"""Public health/status endpoints and operator emergency-stop control."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from ..audit import append_audit
from ..clock import now_iso
from ..deps import get_db, write_session
from ..errors import APIError
from ..schemas import (
    EstopActivate,
    EstopReset,
    HealthResponse,
    SystemStatusResponse,
)
from ..security import OperatorPrincipal, require_admin
from ..system_state import get_system_state

router = APIRouter(prefix="/api/v1", tags=["oversight"])


@router.get("/health", response_model=HealthResponse)
def health(db: Session = Depends(get_db)) -> HealthResponse:
    try:
        db.execute(text("SELECT 1"))
    except SQLAlchemyError as exc:
        raise APIError(503, "database_unavailable", "Database is unavailable.") from exc
    return HealthResponse(status="ok")


@router.get("/system/status", response_model=SystemStatusResponse)
def system_status(db: Session = Depends(get_db)) -> SystemStatusResponse:
    state = get_system_state(db)
    return SystemStatusResponse(
        estop_active=bool(state.estop_active),
        estop_reason=state.estop_reason,
        estop_at=state.estop_at,
        server_time=now_iso(),
    )


@router.post("/system/estop", response_model=SystemStatusResponse)
def activate_estop(
    request: Request,
    payload: EstopActivate,
    operator: OperatorPrincipal = Depends(require_admin),
) -> SystemStatusResponse:
    """Activate the global emergency stop (operator only).

    Idempotent: activating while already active returns the current state
    without changing the reason/timestamp or appending another audit entry.
    """
    with write_session(request) as db:
        state = get_system_state(db)
        if not state.estop_active:
            now_text = now_iso()
            state.estop_active = True
            state.estop_reason = payload.reason
            state.estop_by = operator.actor_id
            state.estop_at = now_text
            state.updated_at = now_text
            append_audit(
                db,
                actor_type=operator.actor_type,
                actor_id=operator.actor_id,
                action="system.estop_activated",
                entity_type="system_state",
                entity_id="1",
                data={"reason": payload.reason, "at": now_text},
            )
            db.commit()
        return SystemStatusResponse(
            estop_active=bool(state.estop_active),
            estop_reason=state.estop_reason,
            estop_at=state.estop_at,
            server_time=now_iso(),
        )


@router.post("/system/estop/resume", response_model=SystemStatusResponse)
@router.post(
    "/system/estop/reset",
    response_model=SystemStatusResponse,
    include_in_schema=False,
)
def reset_estop(
    request: Request,
    payload: EstopReset | None = None,
    operator: OperatorPrincipal = Depends(require_admin),
) -> SystemStatusResponse:
    """Clear the global emergency stop (operator only).

    Clearing only flips the flag and audits the reset. It never restarts
    workers, assigns agents or advances interrupted assignments; stopped
    workers stay stopped until explicitly restarted by their operator.
    Idempotent when the system is already running.
    """
    with write_session(request) as db:
        state = get_system_state(db)
        if state.estop_active:
            now_text = now_iso()
            reason = payload.reason if payload is not None else None
            state.estop_active = False
            state.estop_reason = None
            state.estop_by = None
            state.estop_at = None
            state.updated_at = now_text
            append_audit(
                db,
                actor_type=operator.actor_type,
                actor_id=operator.actor_id,
                action="system.estop_cleared",
                entity_type="system_state",
                entity_id="1",
                data={"reason": reason, "at": now_text},
            )
            db.commit()
        return SystemStatusResponse(
            estop_active=bool(state.estop_active),
            estop_reason=state.estop_reason,
            estop_at=state.estop_at,
            server_time=now_iso(),
        )
