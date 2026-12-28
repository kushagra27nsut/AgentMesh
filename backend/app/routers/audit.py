"""Operator-only audit log query and integrity verification endpoints."""

from __future__ import annotations

import json
from typing import Any

from fastapi import APIRouter, Depends, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..audit import verify_audit_chain
from ..config import Settings
from ..deps import get_db, get_settings
from ..models import AuditLog
from ..schemas import AuditEntry, AuditListResponse, AuditVerifyResponse
from ..security import OperatorPrincipal, require_admin

router = APIRouter(prefix="/api/v1/audit", tags=["audit"])


def _audit_entry(entry: AuditLog) -> AuditEntry:
    try:
        parsed = json.loads(entry.data_json)
    except (json.JSONDecodeError, TypeError):
        parsed = {"_corrupt": True}
    if not isinstance(parsed, dict):
        parsed = {"_value": parsed}
    return AuditEntry(
        id=entry.id,
        ts=entry.ts,
        actor_type=entry.actor_type,
        actor_id=entry.actor_id,
        action=entry.action,
        entity_type=entry.entity_type,
        entity_id=entry.entity_id,
        task_id=entry.task_id,
        data=parsed,
        prev_hash=entry.prev_hash,
        entry_hash=entry.entry_hash,
    )


@router.get("", response_model=AuditListResponse)
def list_audit_entries(
    after_id: int = Query(default=0, ge=0),
    limit: int | None = Query(default=None, ge=1),
    action: str | None = Query(default=None, min_length=1, max_length=64),
    task_id: str | None = Query(default=None, min_length=1, max_length=64),
    _operator: OperatorPrincipal = Depends(require_admin),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> AuditListResponse:
    effective_limit = min(limit or settings.audit_default_limit, settings.audit_max_limit)
    statement = select(AuditLog).where(AuditLog.id > after_id)
    if action is not None:
        statement = statement.where(AuditLog.action == action)
    if task_id is not None:
        statement = statement.where(AuditLog.task_id == task_id)
    statement = statement.order_by(AuditLog.id.asc()).limit(effective_limit)
    entries = db.execute(statement).scalars().all()
    items = [_audit_entry(entry) for entry in entries]
    next_after_id = entries[-1].id if entries else after_id
    return AuditListResponse(items=items, next_after_id=next_after_id)


@router.get("/verify", response_model=AuditVerifyResponse)
def verify_audit(
    _operator: OperatorPrincipal = Depends(require_admin),
    db: Session = Depends(get_db),
) -> AuditVerifyResponse:
    result = verify_audit_chain(db)
    return AuditVerifyResponse(
        valid=result.valid,
        checked=result.checked,
        first_bad_id=result.first_bad_id,
        reason=result.reason,
    )
