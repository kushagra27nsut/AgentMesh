"""Shared FastAPI dependencies backed by per-app state."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

from fastapi import Request
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from .config import Settings


def get_settings(request: Request) -> Settings:
    return request.app.state.settings


def get_engine(request: Request) -> Engine:
    return request.app.state.engine


def get_session_factory(request: Request) -> sessionmaker[Session]:
    return request.app.state.session_factory


def get_db(request: Request) -> Iterator[Session]:
    session: Session = request.app.state.session_factory()
    try:
        yield session
    finally:
        session.close()


@contextmanager
def write_session(request: Request) -> Iterator[Session]:
    """Open a mutating session while holding the per-app write lock.

    SQLite has one writer at a time. Mutating endpoints must do all reads of
    chain/state, writes and the commit inside this context so audit hash-chain
    appends cannot fork when sync handlers run concurrently in the threadpool.
    Authentication helpers take the same lock for their short standalone writes
    before the endpoint handler starts.
    """
    with request.app.state.write_lock:
        session: Session = request.app.state.session_factory()
        try:
            yield session
        finally:
            session.close()
