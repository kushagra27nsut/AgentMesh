"""Emergency-stop guard and agent-update exception helpers.

The single-row ``system_state`` flag is the source of truth. Every protected
work mutation calls :func:`ensure_not_estopped` inside its existing
``write_session`` block, so the flag read and the mutation (or rejection audit)
share one write-locked transaction. No separate lock or connection is used.
"""

from __future__ import annotations

from typing import Any

from fastapi import Request
from sqlalchemy.orm import Session

from .audit import append_audit
from .clock import now_iso
from .errors import APIError
from .models import Agent
from .system_state import get_system_state


def ensure_not_estopped(
    db: Session,
    request: Request | None = None,
    *,
    actor_type: str,
    actor_id: str,
    operation: str,
    method: str | None = None,
    path: str | None = None,
    task_id: str | None = None,
    allow_when_estopped: bool = False,
    extra: dict[str, Any] | None = None,
) -> None:
    """Reject a protected work mutation while the emergency stop is active.

    Call this inside ``write_session`` before any business mutation.

    - Flag inactive: returns without committing, so the caller's mutation and
      audit entry commit atomically in the same transaction.
    - Flag active and not exempt: appends a ``system.estop_blocked`` audit
      entry, commits that audit entry up to the anchor, then raises HTTP 423.
      No business state is changed.
    """
    state = get_system_state(db)
    if not state.estop_active or allow_when_estopped:
        return

    blocked_at = now_iso()
    resolved_method = (method or (request.method if request is not None else "")).upper()
    resolved_path = path if path is not None else (request.url.path if request is not None else "")
    audit_data: dict[str, Any] = {
        "operation": operation,
        "method": resolved_method,
        "path": resolved_path,
        "estop_reason": state.estop_reason,
        "estop_at": state.estop_at,
        "blocked_at": blocked_at,
    }
    if extra:
        audit_data.update(extra)

    append_audit(
        db,
        actor_type=actor_type,
        actor_id=actor_id,
        action="system.estop_blocked",
        entity_type="system_state",
        entity_id="1",
        task_id=task_id,
        data=audit_data,
    )
    # The handler raises immediately after this guard, so commit the rejection
    # audit here; business mutations never run and the chain anchor advances
    # atomically with the audit row.
    db.commit()
    raise APIError(
        423,
        "emergency_stop_active",
        "Emergency stop is active; work mutations are disabled.",
        details={"reason": state.estop_reason, "estop_at": state.estop_at},
    )


def is_suspension_or_revocation_update(agent: Agent, updates: dict[str, Any]) -> bool:
    """Return True only when an operator PATCH merely suspends or revokes.

    Allowed during an emergency stop: setting ``status`` to ``suspended``
    (or leaving it unchanged) and removing permissions (new permissions must
    be a subset of the current set). Any other effective change - reactivation,
    renaming, capability change, trust bootstrap change or permission grant -
    is not an exemption.
    """
    for field_name in ("name", "description", "capabilities"):
        if field_name in updates and updates[field_name] != getattr(agent, field_name):
            return False

    if "trust_score" in updates and updates["trust_score"] is not None:
        if float(updates["trust_score"]) != float(agent.bootstrap_trust_score):
            return False

    if "status" in updates:
        new_status = updates["status"]
        if new_status != agent.status and new_status != "suspended":
            return False

    if "permissions" in updates:
        new_permissions = updates["permissions"]
        if new_permissions is None or not set(new_permissions).issubset(
            set(agent.permissions)
        ):
            return False

    return True
