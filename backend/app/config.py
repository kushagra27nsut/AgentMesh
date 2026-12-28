"""Application configuration loaded from environment variables."""

from __future__ import annotations

import math
import os
from dataclasses import dataclass

DEFAULT_DATABASE_URL = "sqlite:///./data/agentmesh.db"
DEFAULT_AGENT_ONLINE_SECONDS = 15
DEFAULT_AGENT_HEARTBEAT_INTERVAL_SECONDS = 5
DEFAULT_AUTH_TIMESTAMP_WINDOW_SECONDS = 120
DEFAULT_AUDIT_DEFAULT_LIMIT = 100
DEFAULT_AUDIT_MAX_LIMIT = 500
DEFAULT_TRUST_THRESHOLD = 0.5

ENV_ADMIN_TOKEN = "AGENTMESH_ADMIN_TOKEN"
ENV_DATABASE_URL = "AGENTMESH_DATABASE_URL"
ENV_AGENT_ONLINE_SECONDS = "AGENTMESH_AGENT_ONLINE_SECONDS"
ENV_AGENT_HEARTBEAT_INTERVAL_SECONDS = "AGENTMESH_AGENT_HEARTBEAT_INTERVAL_SECONDS"
ENV_AUTH_TIMESTAMP_WINDOW_SECONDS = "AGENTMESH_AUTH_TIMESTAMP_WINDOW_SECONDS"
ENV_AUDIT_DEFAULT_LIMIT = "AGENTMESH_AUDIT_DEFAULT_LIMIT"
ENV_AUDIT_MAX_LIMIT = "AGENTMESH_AUDIT_MAX_LIMIT"
ENV_TRUST_THRESHOLD = "AGENTMESH_TRUST_THRESHOLD"

MIN_ADMIN_TOKEN_LENGTH = 16


def _env_int(name: str, default: int) -> int:
    raw = os.environ.get(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        return int(raw)
    except ValueError as exc:
        raise ValueError(f"{name} must be an integer") from exc


def _env_float(name: str, default: float) -> float:
    raw = os.environ.get(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        value = float(raw)
    except ValueError as exc:
        raise ValueError(f"{name} must be a number") from exc
    if not math.isfinite(value):
        raise ValueError(f"{name} must be a finite number")
    return value


@dataclass(frozen=True)
class Settings:
    """Validated runtime settings. The admin token is never logged."""

    admin_token: str
    database_url: str = DEFAULT_DATABASE_URL
    agent_online_seconds: int = DEFAULT_AGENT_ONLINE_SECONDS
    agent_heartbeat_interval_seconds: int = DEFAULT_AGENT_HEARTBEAT_INTERVAL_SECONDS
    auth_timestamp_window_seconds: int = DEFAULT_AUTH_TIMESTAMP_WINDOW_SECONDS
    audit_default_limit: int = DEFAULT_AUDIT_DEFAULT_LIMIT
    audit_max_limit: int = DEFAULT_AUDIT_MAX_LIMIT
    trust_threshold: float = DEFAULT_TRUST_THRESHOLD

    def __post_init__(self) -> None:
        if not isinstance(self.admin_token, str) or len(self.admin_token) < MIN_ADMIN_TOKEN_LENGTH:
            raise ValueError(
                f"admin_token must be at least {MIN_ADMIN_TOKEN_LENGTH} characters; "
                f"set {ENV_ADMIN_TOKEN}"
            )
        if not isinstance(self.database_url, str) or not self.database_url.startswith("sqlite:///"):
            raise ValueError("database_url must be a SQLite URL beginning with 'sqlite:///'")

        positive = {
            "agent_online_seconds": self.agent_online_seconds,
            "agent_heartbeat_interval_seconds": self.agent_heartbeat_interval_seconds,
            "auth_timestamp_window_seconds": self.auth_timestamp_window_seconds,
            "audit_default_limit": self.audit_default_limit,
            "audit_max_limit": self.audit_max_limit,
        }
        for name, value in positive.items():
            if isinstance(value, bool) or not isinstance(value, int) or value < 1:
                raise ValueError(f"{name} must be a positive integer")

        if self.agent_heartbeat_interval_seconds >= self.agent_online_seconds:
            raise ValueError("agent_heartbeat_interval_seconds must be less than agent_online_seconds")
        if self.audit_default_limit > self.audit_max_limit:
            raise ValueError("audit_default_limit cannot exceed audit_max_limit")
        if (
            isinstance(self.trust_threshold, bool)
            or not isinstance(self.trust_threshold, (int, float))
            or not math.isfinite(self.trust_threshold)
            or not 0.0 <= float(self.trust_threshold) <= 1.0
        ):
            raise ValueError("trust_threshold must be a finite number between 0.0 and 1.0")
        object.__setattr__(self, "trust_threshold", float(self.trust_threshold))

    @classmethod
    def from_env(cls) -> "Settings":
        token = os.environ.get(ENV_ADMIN_TOKEN, "").strip()
        return cls(
            admin_token=token,
            database_url=os.environ.get(ENV_DATABASE_URL, DEFAULT_DATABASE_URL),
            agent_online_seconds=_env_int(ENV_AGENT_ONLINE_SECONDS, DEFAULT_AGENT_ONLINE_SECONDS),
            agent_heartbeat_interval_seconds=_env_int(
                ENV_AGENT_HEARTBEAT_INTERVAL_SECONDS, DEFAULT_AGENT_HEARTBEAT_INTERVAL_SECONDS
            ),
            auth_timestamp_window_seconds=_env_int(
                ENV_AUTH_TIMESTAMP_WINDOW_SECONDS, DEFAULT_AUTH_TIMESTAMP_WINDOW_SECONDS
            ),
            audit_default_limit=_env_int(ENV_AUDIT_DEFAULT_LIMIT, DEFAULT_AUDIT_DEFAULT_LIMIT),
            audit_max_limit=_env_int(ENV_AUDIT_MAX_LIMIT, DEFAULT_AUDIT_MAX_LIMIT),
            trust_threshold=_env_float(ENV_TRUST_THRESHOLD, DEFAULT_TRUST_THRESHOLD),
        )
