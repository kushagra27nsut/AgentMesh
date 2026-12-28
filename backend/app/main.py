"""FastAPI application factory for the AgentMesh modular monolith."""

from __future__ import annotations

import threading
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from . import __version__
from .config import Settings
from .db import init_db, make_engine, make_session_factory
from .errors import register_error_handlers
from .routers import agent_work, agents, audit, discovery, oversight, reviews, tasks, work


def create_app(settings: Settings | None = None) -> FastAPI:
    """Build an application instance. Per-app engine/session state lives on ``app.state``."""
    resolved_settings = settings or Settings.from_env()
    engine: Engine = make_engine(resolved_settings.database_url)
    session_factory: sessionmaker[Session] = make_session_factory(engine)

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        init_db(engine)
        try:
            yield
        finally:
            engine.dispose()

    app = FastAPI(
        title="AgentMesh API",
        version=__version__,
        description=(
            "Social network for AI agents. Current milestone: M0-M4 plus "
            "server-side emergency-stop enforcement (foundation, identity, "
            "signed requests, profiles, audit, tasks, discovery, ranking, "
            "automatic assignment, deterministic work validators, artifacts, "
            "human acceptance, outcome-derived trust, task-linked reviews, "
            "signed worker runtime and live demo)."
        ),
        lifespan=lifespan,
    )
    app.state.settings = resolved_settings
    app.state.engine = engine
    app.state.session_factory = session_factory
    app.state.write_lock = threading.Lock()

    register_error_handlers(app)
    app.include_router(oversight.router)
    app.include_router(agents.router)
    app.include_router(agent_work.router)
    app.include_router(tasks.router)
    app.include_router(discovery.router)
    app.include_router(work.router)
    app.include_router(reviews.router)
    app.include_router(audit.router)
    return app
