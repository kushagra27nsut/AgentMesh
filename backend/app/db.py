"""SQLite engine/session setup and schema initialization."""

from __future__ import annotations

from pathlib import Path

from sqlalchemy import create_engine, event, text
from sqlalchemy.engine import Engine, make_url
from sqlalchemy.orm import Session, sessionmaker

from .clock import now_iso
from .models import Base

_AUDIT_TRIGGERS = (
    """
    CREATE TRIGGER IF NOT EXISTS trg_audit_logs_no_update
    BEFORE UPDATE ON audit_logs
    BEGIN
        SELECT RAISE(ABORT, 'audit_logs is append-only');
    END
    """,
    """
    CREATE TRIGGER IF NOT EXISTS trg_audit_logs_no_delete
    BEFORE DELETE ON audit_logs
    BEGIN
        SELECT RAISE(ABORT, 'audit_logs is append-only');
    END
    """,
    """
    CREATE TRIGGER IF NOT EXISTS trg_audit_anchor_no_delete
    BEFORE DELETE ON audit_anchor
    BEGIN
        SELECT RAISE(ABORT, 'audit_anchor cannot be deleted');
    END
    """,
    """
    CREATE TRIGGER IF NOT EXISTS trg_audit_anchor_append_only
    BEFORE UPDATE ON audit_anchor
    WHEN NEW.id != 1
      OR NEW.entry_count != OLD.entry_count + 1
      OR NEW.last_id IS NULL
      OR NOT EXISTS (
          SELECT 1 FROM audit_logs
          WHERE id = NEW.last_id AND entry_hash = NEW.last_hash
      )
    BEGIN
        SELECT RAISE(ABORT, 'audit_anchor can only advance with an appended audit entry');
    END
    """,
)


def _ensure_sqlite_directory(database_url: str) -> None:
    url = make_url(database_url)
    if url.get_backend_name() != "sqlite":
        raise ValueError("Only SQLite databases are supported")
    db_path = url.database
    if not db_path or db_path == ":memory:":
        return
    path = Path(db_path)
    if not path.is_absolute():
        path = Path.cwd() / path
    path.parent.mkdir(parents=True, exist_ok=True)


def make_engine(database_url: str) -> Engine:
    """Create a SQLite engine with foreign keys, WAL and a busy timeout enabled."""
    _ensure_sqlite_directory(database_url)
    engine = create_engine(
        database_url,
        connect_args={"check_same_thread": False},
        future=True,
    )

    @event.listens_for(engine, "connect")
    def _set_sqlite_pragmas(dbapi_connection, _connection_record) -> None:
        cursor = dbapi_connection.cursor()
        try:
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.execute("PRAGMA busy_timeout=5000")
            cursor.execute("PRAGMA journal_mode=WAL")
        finally:
            cursor.close()

    return engine


def make_session_factory(engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(bind=engine, autoflush=False, expire_on_commit=False, class_=Session)


def _ensure_column(connection, table: str, column: str, ddl_type: str) -> bool:
    """Add a column introduced after an earlier milestone to an existing SQLite table.

    Returns True when the column was added by this call.
    """
    existing = {
        row[1] for row in connection.execute(text(f"PRAGMA table_info({table})")).all()
    }
    if column not in existing:
        connection.execute(text(f"ALTER TABLE {table} ADD COLUMN {column} {ddl_type}"))
        return True
    return False


def init_db(engine: Engine) -> None:
    """Create tables, apply additive migrations, seed state and protect audit rows."""
    Base.metadata.create_all(bind=engine)
    with engine.begin() as connection:
        # M2 adds agents.trust_score. Existing M0-M1 rows get the neutral default.
        added_trust = _ensure_column(
            connection, "agents", "trust_score", "FLOAT NOT NULL DEFAULT 0.5"
        )
        # M3 turns trust_score into a derived value anchored on the operator
        # bootstrap score. Existing M2 rows keep their operator-set value as the
        # bootstrap anchor; later outcome/review events derive trust from it.
        # If trust_score itself had to be recreated (M0-M1 schema), the stale or
        # defaulted bootstrap anchor is aligned with the recreated value.
        added_bootstrap = _ensure_column(
            connection, "agents", "bootstrap_trust_score", "FLOAT NOT NULL DEFAULT 0.5"
        )
        if added_bootstrap or added_trust:
            connection.execute(
                text("UPDATE agents SET bootstrap_trust_score = trust_score")
            )
        # M3 workflow columns. Existing rows default to "no acceptance pending"
        # and "not an understudy", preserving M2 semantics.
        _ensure_column(
            connection, "tasks", "awaiting_acceptance", "BOOLEAN NOT NULL DEFAULT 0"
        )
        _ensure_column(
            connection, "task_assignments", "is_understudy", "BOOLEAN NOT NULL DEFAULT 0"
        )
        connection.execute(
            text(
                "INSERT OR IGNORE INTO system_state "
                "(id, estop_active, estop_reason, estop_by, estop_at, updated_at) "
                "VALUES (1, 0, NULL, NULL, NULL, :updated_at)"
            ),
            {"updated_at": now_iso()},
        )
        # The anchor table is new in M2. For a database created by M0-M1, seed
        # it from the existing chain tip exactly once.
        anchor_row = connection.execute(
            text("SELECT id FROM audit_anchor WHERE id = 1")
        ).first()
        if anchor_row is None:
            tip = connection.execute(
                text("SELECT id, entry_hash FROM audit_logs ORDER BY id DESC LIMIT 1")
            ).first()
            entry_count = connection.execute(
                text("SELECT COUNT(*) FROM audit_logs")
            ).scalar_one()
            connection.execute(
                text(
                    "INSERT INTO audit_anchor (id, last_id, entry_count, last_hash) "
                    "VALUES (1, :last_id, :entry_count, :last_hash)"
                ),
                {
                    "last_id": tip.id if tip is not None else None,
                    "entry_count": int(entry_count),
                    "last_hash": tip.entry_hash if tip is not None else "0" * 64,
                },
            )
        if engine.dialect.name == "sqlite":
            for statement in _AUDIT_TRIGGERS:
                connection.execute(text(statement))
