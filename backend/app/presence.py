"""Presence helpers shared by profile reads, discovery and assignment."""

from __future__ import annotations

from datetime import datetime

from .clock import from_iso, utc_now
from .models import Agent


def presence_age_seconds(agent: Agent, now: datetime | None = None) -> float | None:
    """Seconds since the last heartbeat, or None if the agent never heartbeated."""
    if not agent.last_seen_at:
        return None
    reference = now or utc_now()
    return (reference - from_iso(agent.last_seen_at)).total_seconds()


def is_agent_online(agent: Agent, online_seconds: int, now: datetime | None = None) -> bool:
    age = presence_age_seconds(agent, now)
    return age is not None and age <= online_seconds
