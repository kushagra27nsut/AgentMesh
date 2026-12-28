"""Append-only, hash-chained audit trail.

Entries are chained in autoincrement order. Each entry hash covers the previous
entry hash plus the canonical JSON of this entry's fields. The hash is computed
over the stored ``data_json`` string verbatim so any byte change is detected.
"""

from __future__ import annotations

import hashlib
import json
import logging
from dataclasses import dataclass
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from .clock import now_iso
from .models import AuditAnchor, AuditLog

logger = logging.getLogger(__name__)

GENESIS_HASH = "0" * 64
AUDIT_HASH_VERSION = "agentmesh-audit-v1"


def canonical_json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)


def compute_entry_hash(
    *,
    ts: str,
    actor_type: str,
    actor_id: str,
    action: str,
    entity_type: str | None,
    entity_id: str | None,
    task_id: str | None,
    data_json: str,
    prev_hash: str,
) -> str:
    core = {
        "ts": ts,
        "actor_type": actor_type,
        "actor_id": actor_id,
        "action": action,
        "entity_type": entity_type,
        "entity_id": entity_id,
        "task_id": task_id,
        "data_json": data_json,
    }
    payload = f"{AUDIT_HASH_VERSION}\n{prev_hash}\n{canonical_json(core)}"
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def append_audit(
    session: Session,
    *,
    actor_type: str,
    actor_id: str,
    action: str,
    entity_type: str | None = None,
    entity_id: str | None = None,
    task_id: str | None = None,
    data: dict[str, Any] | None = None,
) -> AuditLog:
    """Append an audit entry inside the caller's transaction.

    The caller is responsible for committing, so the business change and its
    audit entry succeed or roll back together. Mutating endpoints run inside
    ``deps.write_session`` so chain reads and commits are serialized.
    """
    last = session.execute(
        select(AuditLog).order_by(AuditLog.id.desc()).limit(1)
    ).scalar_one_or_none()
    prev_hash = last.entry_hash if last is not None else GENESIS_HASH

    ts = now_iso()
    data_json = canonical_json(data or {})
    entry_hash = compute_entry_hash(
        ts=ts,
        actor_type=actor_type,
        actor_id=actor_id,
        action=action,
        entity_type=entity_type,
        entity_id=entity_id,
        task_id=task_id,
        data_json=data_json,
        prev_hash=prev_hash,
    )
    entry = AuditLog(
        ts=ts,
        actor_type=actor_type,
        actor_id=actor_id,
        action=action,
        entity_type=entity_type,
        entity_id=entity_id,
        task_id=task_id,
        data_json=data_json,
        prev_hash=prev_hash,
        entry_hash=entry_hash,
    )
    session.add(entry)
    session.flush()

    # Advance the chain-tip anchor in the same transaction. The anchor lives
    # outside audit_logs so deleting the newest row(s) cannot leave a valid-looking
    # truncated chain. A SQLite trigger restricts updates to genuine appends.
    anchor = session.get(AuditAnchor, 1)
    if anchor is None:
        total = session.execute(select(func.count()).select_from(AuditLog)).scalar_one()
        session.add(
            AuditAnchor(
                id=1,
                last_id=entry.id,
                entry_count=int(total),
                last_hash=entry.entry_hash,
            )
        )
    else:
        anchor.last_id = entry.id
        anchor.entry_count += 1
        anchor.last_hash = entry.entry_hash
    session.flush()
    return entry


def append_audit_standalone(
    session_factory: sessionmaker[Session],
    *,
    actor_type: str,
    actor_id: str,
    action: str,
    entity_type: str | None = None,
    entity_id: str | None = None,
    task_id: str | None = None,
    data: dict[str, Any] | None = None,
) -> bool:
    """Best-effort append in its own transaction, used for rejected authentication attempts.

    Returns True if the entry was committed. Failures are logged and never replace
    the original 401/403 response with a 500.
    """
    session = session_factory()
    try:
        append_audit(
            session,
            actor_type=actor_type,
            actor_id=actor_id,
            action=action,
            entity_type=entity_type,
            entity_id=entity_id,
            task_id=task_id,
            data=data,
        )
        session.commit()
        return True
    except Exception:  # pragma: no cover - defensive best-effort path
        session.rollback()
        logger.exception("Failed to append standalone audit entry for action %s", action)
        return False
    finally:
        session.close()


def verify_audit_chain(session: Session) -> "AuditChainResult":
    entries = session.execute(select(AuditLog).order_by(AuditLog.id.asc())).scalars().all()
    expected_prev = GENESIS_HASH
    checked = 0
    for entry in entries:
        checked += 1
        if entry.prev_hash != expected_prev:
            return AuditChainResult(
                valid=False,
                checked=checked,
                first_bad_id=entry.id,
                reason="prev_hash_mismatch",
            )
        expected_entry_hash = compute_entry_hash(
            ts=entry.ts,
            actor_type=entry.actor_type,
            actor_id=entry.actor_id,
            action=entry.action,
            entity_type=entry.entity_type,
            entity_id=entry.entity_id,
            task_id=entry.task_id,
            data_json=entry.data_json,
            prev_hash=entry.prev_hash,
        )
        if entry.entry_hash != expected_entry_hash:
            return AuditChainResult(
                valid=False,
                checked=checked,
                first_bad_id=entry.id,
                reason="entry_hash_mismatch",
            )
        expected_prev = entry.entry_hash

    # The hash chain alone proves the remaining rows are internally consistent;
    # the anchor proves the chain was not truncated at the tail.
    anchor = session.get(AuditAnchor, 1)
    actual_last_id = entries[-1].id if entries else None
    if anchor is None:
        return AuditChainResult(
            valid=False,
            checked=checked,
            first_bad_id=actual_last_id,
            reason="audit_anchor_missing",
        )
    if anchor.entry_count != checked or anchor.last_id != actual_last_id:
        return AuditChainResult(
            valid=False,
            checked=checked,
            first_bad_id=anchor.last_id if anchor.last_id != actual_last_id else actual_last_id,
            reason="audit_tail_mismatch",
        )
    if anchor.last_hash != expected_prev:
        return AuditChainResult(
            valid=False,
            checked=checked,
            first_bad_id=actual_last_id,
            reason="audit_anchor_mismatch",
        )
    return AuditChainResult(valid=True, checked=checked)


@dataclass(frozen=True)
class AuditChainResult:
    valid: bool
    checked: int
    first_bad_id: int | None = None
    reason: str | None = None
