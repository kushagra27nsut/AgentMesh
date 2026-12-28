"""Operator and agent authentication.

- Operator APIs use a single bearer token from configuration.
- Agent APIs use real Ed25519 signatures over a canonical request plus a
  timestamp window and a one-time nonce stored in SQLite.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import re
import secrets
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from fastapi import Depends, Request
from sqlalchemy import delete, insert
from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .audit import append_audit_standalone
from .clock import epoch_seconds, to_iso
from .config import Settings
from .deps import get_db, get_engine, get_settings
from .errors import APIError
from .models import Agent, AuthNonce

HEADER_AGENT_ID = "X-Agent-Id"
HEADER_TIMESTAMP = "X-Timestamp"
HEADER_NONCE = "X-Nonce"
HEADER_SIGNATURE = "X-Signature"

SIGNATURE_CONTEXT = "agentmesh-agent-request-v1"
_NONCE_RE = re.compile(r"^[A-Za-z0-9_-]{8,128}$")
_TIMESTAMP_RE = re.compile(r"^[0-9]{1,12}$")

MAX_AGENT_ID_LENGTH = 64
MAX_SIGNATURE_B64_LENGTH = 512


def decode_public_key(public_key_b64: str) -> bytes:
    """Decode a standard padded base64 Ed25519 public key and require 32 raw bytes."""
    if not isinstance(public_key_b64, str) or not public_key_b64:
        raise ValueError("public_key must be a non-empty base64 string")
    try:
        raw = base64.b64decode(public_key_b64.encode("ascii"), validate=True)
    except (binascii.Error, UnicodeEncodeError, ValueError) as exc:
        raise ValueError("public_key must be valid base64") from exc
    if len(raw) != 32:
        raise ValueError("public_key must decode to exactly 32 bytes (raw Ed25519 public key)")
    return raw


def fingerprint_public_key(public_key_b64: str) -> str:
    """Stable identity fingerprint: SHA-256 hex of the raw 32-byte public key."""
    return hashlib.sha256(decode_public_key(public_key_b64)).hexdigest()


def verify_ed25519(public_key_b64: str, signature_b64: str, message: bytes) -> bool:
    """Return True only for a valid base64 Ed25519 signature over ``message``."""
    try:
        public_key_bytes = decode_public_key(public_key_b64)
    except ValueError:
        return False
    if not isinstance(signature_b64, str) or not signature_b64:
        return False
    if len(signature_b64) > MAX_SIGNATURE_B64_LENGTH:
        return False
    try:
        signature = base64.b64decode(signature_b64.encode("ascii"), validate=True)
    except (binascii.Error, UnicodeEncodeError, ValueError):
        return False
    if len(signature) != 64:
        return False
    try:
        Ed25519PublicKey.from_public_bytes(public_key_bytes).verify(signature, message)
        return True
    except (InvalidSignature, ValueError):
        return False


def canonical_request_bytes(
    *,
    method: str,
    path: str,
    query: str,
    body: bytes,
    timestamp: str,
    nonce: str,
) -> bytes:
    """Build the exact byte string an agent signs.

    Lines are joined with ``\\n`` (no trailing newline):
      agentmesh-agent-request-v1
      METHOD
      /path[?raw-query]
      sha256_hex(body)
      unix_timestamp_seconds
      nonce
    """
    body_hash = hashlib.sha256(body).hexdigest()
    target = f"{path}?{query}" if query else path
    lines = [SIGNATURE_CONTEXT, method.upper(), target, body_hash, timestamp, nonce]
    return "\n".join(lines).encode("utf-8")


@dataclass(frozen=True)
class OperatorPrincipal:
    actor_type: str = "operator"
    actor_id: str = "operator"


@dataclass(frozen=True)
class AgentPrincipal:
    agent_id: str
    owner_id: str
    name: str
    permissions: tuple[str, ...]


def require_admin(
    request: Request,
    settings: Settings = Depends(get_settings),
) -> OperatorPrincipal:
    """Validate ``Authorization: Bearer <admin token>`` in constant time."""
    authorization = request.headers.get("authorization")
    if not authorization:
        raise APIError(
            401,
            "admin_auth_required",
            "Admin bearer token is required.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    scheme, separator, token = authorization.partition(" ")
    if (
        separator != " "
        or scheme.lower() != "bearer"
        or not token
        or not secrets.compare_digest(token, settings.admin_token)
    ):
        raise APIError(
            401,
            "admin_auth_invalid",
            "Invalid admin bearer token.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return OperatorPrincipal()


def _audit_security_event(
    request: Request,
    *,
    actor_id: str,
    action: str,
    claimed_agent_id: str | None,
    data: dict[str, Any],
) -> None:
    with request.app.state.write_lock:
        append_audit_standalone(
            request.app.state.session_factory,
            actor_type="agent" if claimed_agent_id else "anonymous",
            actor_id=actor_id,
            action=action,
            entity_type="agent" if claimed_agent_id else None,
            entity_id=claimed_agent_id,
            data={"method": request.method, "path": request.url.path, **data},
        )


def _reject_agent_auth(
    request: Request,
    *,
    status_code: int,
    code: str,
    message: str,
    claimed_agent_id: str | None,
    extra: dict[str, Any] | None = None,
) -> None:
    actor_id = (claimed_agent_id or "unknown")[:64]
    _audit_security_event(
        request,
        actor_id=actor_id,
        action="auth.failed",
        claimed_agent_id=claimed_agent_id[:64] if claimed_agent_id else None,
        data={"reason": code, **(extra or {})},
    )
    raise APIError(status_code, code, message, details=extra)


def _reserve_nonce(
    engine: Engine,
    *,
    agent_id: str,
    nonce: str,
    now_epoch: int,
    timestamp_epoch: int,
    window_seconds: int,
) -> bool:
    """Spend a nonce in an independent transaction. Returns False if already spent.

    A request may carry a timestamp up to ``window_seconds`` in the future, so
    the nonce must stay recorded until that timestamp itself becomes stale.
    Expiring at ``now + window`` would let a future-dated request be replayed
    after the nonce is cleaned up but before its timestamp is rejected.
    """
    now_iso = to_iso(datetime.fromtimestamp(now_epoch, tz=timezone.utc))
    retain_until = max(now_epoch, timestamp_epoch) + window_seconds + 1
    expires_iso = to_iso(datetime.fromtimestamp(retain_until, tz=timezone.utc))
    try:
        with engine.begin() as connection:
            connection.execute(delete(AuthNonce).where(AuthNonce.expires_at < now_iso))
            connection.execute(
                insert(AuthNonce).values(
                    agent_id=agent_id,
                    nonce=nonce,
                    expires_at=expires_iso,
                )
            )
        return True
    except IntegrityError:
        return False


async def get_current_agent(
    request: Request,
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    engine: Engine = Depends(get_engine),
) -> AgentPrincipal:
    """Authenticate a signed agent request.

    Order: required headers -> timestamp format -> agent lookup -> freshness ->
    Ed25519 signature -> active status -> one-time nonce reservation.
    """
    agent_id = (request.headers.get(HEADER_AGENT_ID) or "").strip()
    timestamp = (request.headers.get(HEADER_TIMESTAMP) or "").strip()
    nonce = (request.headers.get(HEADER_NONCE) or "").strip()
    signature = (request.headers.get(HEADER_SIGNATURE) or "").strip()

    if not agent_id or not timestamp or not nonce or not signature:
        _reject_agent_auth(
            request,
            status_code=401,
            code="missing_agent_credentials",
            message=(
                "Signed agent headers are required: X-Agent-Id, X-Timestamp, "
                "X-Nonce and X-Signature."
            ),
            claimed_agent_id=agent_id or None,
        )

    claimed = agent_id[:MAX_AGENT_ID_LENGTH] if len(agent_id) > MAX_AGENT_ID_LENGTH else agent_id
    if not _TIMESTAMP_RE.fullmatch(timestamp):
        _reject_agent_auth(
            request,
            status_code=401,
            code="invalid_timestamp",
            message="X-Timestamp must be an integer Unix timestamp in seconds.",
            claimed_agent_id=claimed,
        )
    if not _NONCE_RE.fullmatch(nonce):
        _reject_agent_auth(
            request,
            status_code=401,
            code="invalid_nonce",
            message="X-Nonce must be 8-128 characters using A-Z, a-z, 0-9, '_' or '-'.",
            claimed_agent_id=claimed,
        )

    agent = db.get(Agent, agent_id) if len(agent_id) <= MAX_AGENT_ID_LENGTH else None
    if agent is None:
        _reject_agent_auth(
            request,
            status_code=401,
            code="unknown_agent",
            message="Unknown agent identity.",
            claimed_agent_id=claimed,
        )

    now_epoch = epoch_seconds()
    timestamp_epoch = int(timestamp)
    window = settings.auth_timestamp_window_seconds
    if abs(now_epoch - timestamp_epoch) > window:
        _reject_agent_auth(
            request,
            status_code=401,
            code="stale_timestamp",
            message=f"X-Timestamp is outside the allowed +/-{window} second window.",
            claimed_agent_id=agent.id,
        )

    body = await request.body()
    message = canonical_request_bytes(
        method=request.method,
        path=request.url.path,
        query=request.url.query,
        body=body,
        timestamp=timestamp,
        nonce=nonce,
    )
    if not verify_ed25519(agent.public_key, signature, message):
        _reject_agent_auth(
            request,
            status_code=401,
            code="invalid_signature",
            message="Request signature verification failed.",
            claimed_agent_id=agent.id,
        )

    if agent.status != "active":
        _reject_agent_auth(
            request,
            status_code=403,
            code="agent_suspended",
            message="Agent is suspended and cannot act until reactivated by the operator.",
            claimed_agent_id=agent.id,
        )

    with request.app.state.write_lock:
        nonce_reserved = _reserve_nonce(
            engine,
            agent_id=agent.id,
            nonce=nonce,
            now_epoch=now_epoch,
            timestamp_epoch=timestamp_epoch,
            window_seconds=window,
        )
    if not nonce_reserved:
        _reject_agent_auth(
            request,
            status_code=401,
            code="nonce_replayed",
            message="X-Nonce has already been used.",
            claimed_agent_id=agent.id,
        )

    return AgentPrincipal(
        agent_id=agent.id,
        owner_id=agent.owner_id,
        name=agent.name,
        permissions=tuple(agent.permissions),
    )


def require_permission(permission: str) -> Callable[..., AgentPrincipal]:
    """Dependency factory enforcing that the signed agent holds ``permission``."""

    def _dependency(
        request: Request,
        principal: AgentPrincipal = Depends(get_current_agent),
    ) -> AgentPrincipal:
        if permission not in principal.permissions:
            _audit_security_event(
                request,
                actor_id=principal.agent_id,
                action="auth.permission_denied",
                claimed_agent_id=principal.agent_id,
                data={"reason": "missing_permission", "permission": permission},
            )
            raise APIError(
                403,
                "missing_permission",
                f"Agent lacks required permission: {permission}",
                details={"required_permission": permission},
            )
        return principal

    return _dependency
