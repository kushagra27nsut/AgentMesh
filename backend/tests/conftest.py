"""Shared pytest fixtures: isolated SQLite DB per test and a real FastAPI TestClient."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from helpers import RegisteredAgent, create_owner, register_agent

ADMIN_TOKEN = "test-admin-token-0123456789abcdef"
ADMIN_HEADERS = {"Authorization": f"Bearer {ADMIN_TOKEN}"}


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(
        admin_token=ADMIN_TOKEN,
        database_url=f"sqlite:///{(tmp_path / 'agentmesh-test.db').as_posix()}",
        agent_online_seconds=15,
        agent_heartbeat_interval_seconds=5,
        auth_timestamp_window_seconds=120,
        audit_default_limit=100,
        audit_max_limit=500,
    )


@pytest.fixture
def client(settings: Settings) -> Iterator[TestClient]:
    app = create_app(settings)
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture
def admin_headers() -> dict[str, str]:
    return dict(ADMIN_HEADERS)


@pytest.fixture
def owner(client: TestClient, admin_headers: dict[str, str]) -> dict:
    return create_owner(client, admin_headers, "Owner One", "owner@example.test")


@pytest.fixture
def agent(
    client: TestClient,
    admin_headers: dict[str, str],
    owner: dict,
) -> RegisteredAgent:
    return register_agent(
        client,
        admin_headers,
        owner["id"],
        "Scout",
        capabilities=("research",),
        permissions=("work:read",),
    )
