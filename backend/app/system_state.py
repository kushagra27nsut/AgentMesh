"""Access to the single-row global system state."""

from __future__ import annotations

from sqlalchemy.orm import Session

from .clock import now_iso
from .models import SystemState


def get_system_state(session: Session) -> SystemState:
    state = session.get(SystemState, 1)
    if state is None:
        state = SystemState(
            id=1,
            estop_active=False,
            estop_reason=None,
            estop_by=None,
            estop_at=None,
            updated_at=now_iso(),
        )
        session.add(state)
        session.flush()
    return state
