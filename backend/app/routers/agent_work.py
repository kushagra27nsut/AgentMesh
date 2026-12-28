"""Signed heartbeat endpoint (M1 presence; unchanged in M2)."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request

from ..clock import now_iso
from ..config import Settings
from ..deps import get_settings, write_session
from ..errors import APIError
from ..models import Agent
from ..schemas import HeartbeatResponse
from ..security import AgentPrincipal, get_current_agent
from ..system_state import get_system_state

router = APIRouter(prefix="/api/v1", tags=["agent-work"])


@router.post("/agent/heartbeat", response_model=HeartbeatResponse)
def heartbeat(
    request: Request,
    principal: AgentPrincipal = Depends(get_current_agent),
    settings: Settings = Depends(get_settings),
) -> HeartbeatResponse:
    """Update presence and report the current global e-stop flag.

    Heartbeat is an identity operation: it does not require a work permission
    and remains available while an e-stop is active. Suspended agents are
    rejected by signed-request authentication.
    """
    with write_session(request) as db:
        agent = db.get(Agent, principal.agent_id)
        if agent is None:
            raise APIError(401, "unknown_agent", "Unknown agent identity.")
        if agent.status != "active":
            raise APIError(403, "agent_suspended", "Agent is suspended.")

        now = now_iso()
        agent.last_seen_at = now
        db.commit()
        state = get_system_state(db)
        return HeartbeatResponse(
            agent_id=agent.id,
            server_time=now,
            estop_active=bool(state.estop_active),
            heartbeat_interval_seconds=settings.agent_heartbeat_interval_seconds,
        )
